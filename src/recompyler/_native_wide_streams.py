"""Private, bounded integer streams lowered into the standalone frame emitter.

Keep immutable tuples as groups of values and inline closed positional calls.
Only generator locals and count cursors survive a backedge. A terminal consumer
owns the iterator, so a failed guard can retry before any output is visible.
"""
import ast
import sys

from . import _stencil_ops as st
from ._native_tree import fixed, plain
from ._stencil_frames import Compiler, Decline, Slot, require


# Scalar helper indices in native_wide.h. Wide slots are private to a request.
_FROM, _COPY, _ADD, _SUB, _MUL, _FLOOR, _COMPARE, _NARROW = range(320, 328)
_APPEND = 82  # ST_HELPER_LOCAL_APPEND
_BINARY = {ast.Add: _ADD, ast.Sub: _SUB, ast.Mult: _MUL, ast.FloorDiv: _FLOOR}
_WORDS = {_ADD: ("add", st.ST_IADD), _SUB: ("sub", st.ST_ISUB),
          _MUL: ("mul", st.ST_IMUL), _FLOOR: ("floordiv", st.ST_IFLOORDIV)}
_WIDE_CALL_LIMIT = 2_000_000  # rc_wide_helper in native_wide.h
_CMP = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.Gt: ">", ast.LtE: "<=", ast.GtE: ">="}


class Counter:
    def __init__(self, cursor, step):
        self.cursor = cursor
        self.step = step
        self.transform = None


class Producer:
    def __init__(self, function, bindings):
        self.function = function
        self.bindings = bindings


class Slice:
    def __init__(self, stream, bounds):
        self.stream = stream
        self.bounds = bounds


class Sink:
    def __init__(self, kind, source):
        self.kind = kind
        self.source = source


def numeric(value):
    """No stream ownership or pending terminal effects can cross an argument."""
    # A short chain of shared tuples can describe an enormous logical tree.
    pending = [value]
    for _ in range(256):
        if not pending:
            return True
        item = pending.pop()
        if type(item) is tuple:
            pending.extend(item)
        elif type(item) not in (int, Slot):
            return False
    return not pending


class Integers(Compiler):
    def __init__(self, literal):
        super().__init__()
        self.literal = literal
        self.slot(0)  # unused helper operands must never address a list
        self.functions = {}
        self.names = {"list": "list", "sum": "sum", "next": "next", "map": "map", "print": "print"}
        self.numbers = {}
        self.active = set()
        self.wide_constants = {}

    def helper(self, op, x, y=0, dest=None):
        dest = self.alloc() if dest is None else dest
        self.emit(st.ST_CALL_HELPER, x, y, dest, op)
        return dest

    def wide(self, value):
        if type(value) is Slot:
            return value
        require(type(value) is int)
        if value not in self.wide_constants:
            self.wide_constants[value] = (self.slot(value), self.alloc())
        return self.wide_constants[value][1]

    def binary_value(self, op, left, right):
        require(type(op) in _BINARY)
        return self.helper(_BINARY[type(op)], self.wide(left), self.wide(right))

    def member(self, node):
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and self.names.get(node.value.id) == "itertools" and node.attr in ("count", "islice")):
            return node.attr

    def private(self, name):
        return (name not in self.names and name not in self.functions
                and name not in self.numbers and not name.startswith("__"))

    def bind(self, fn, args):
        names = [p.arg for p in (*fn.args.posonlyargs, *fn.args.args)]
        require(fixed(fn.args) and len(names) == len(args) and all(self.private(n) for n in names))
        return dict(zip(names, args))

    def call(self, fn, args):
        require(fn not in self.active and len(self.active) < 12 and all(map(numeric, args)))
        env = self.bind(fn, args)
        self.active.add(fn)
        if isinstance(fn, ast.Lambda):
            value = self.expr(fn.body, env)
        elif isinstance(fn.body[-1], ast.While):
            value = Producer(fn, env)
        else:
            require(isinstance(fn.body[-1], ast.Return))
            for stmt in fn.body[int(ast.get_docstring(fn, clean=False) is not None):-1]:
                require(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1)
                value = self.expr(stmt.value, env)
                require(numeric(value) or type(value) is Counter)
                self.assign(stmt.targets[0], value, env, persistent=False)
            value = self.expr(fn.body[-1].value, env)
        self.active.remove(fn)
        return value

    def advance(self, stream):
        require(type(stream) is Counter)
        previous = self.helper(_COPY, stream.cursor)
        updated = self.helper(_ADD, previous, stream.step)
        self.helper(_COPY, updated, dest=stream.cursor)
        return self.call(stream.transform, [previous]) if stream.transform else previous

    def expr(self, node, env):
        self.budget -= 1
        require(self.budget >= 0)
        number = self.literal(node)
        if type(number) is int:
            require(-(1 << 63) <= number < 1 << 63)
            return number
        if isinstance(node, ast.Name):
            require(node.id in env or node.id in self.numbers)
            return env.get(node.id, self.numbers.get(node.id))
        if isinstance(node, ast.Tuple):
            require(1 <= len(node.elts) <= 16)
            values = tuple(self.expr(item, env) for item in node.elts)
            require(numeric(values))
            return values
        if isinstance(node, ast.BinOp):
            return self.binary_value(node.op, self.expr(node.left, env), self.expr(node.right, env))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return self.binary_value(ast.Sub(), 0, self.expr(node.operand, env))
        require(isinstance(node, ast.Call) and not node.keywords)
        kind = self.member(node.func)
        if kind == "map":
            require(len(node.args) == 2)
            f, source = node.args
            if isinstance(f, ast.Name):
                f = self.functions.get(f.id)
            require(isinstance(f, (ast.Lambda, ast.FunctionDef)))
            cursor = self.expr(source, env)
            require(type(cursor) is Counter and cursor.transform is None and isinstance(source, ast.Call))
            cursor.transform = f
            return cursor
        args = [self.expr(arg, env) for arg in node.args]
        if kind == "count":
            require(len(args) <= 2)
            x = self.wide(args[0] if args else 0)
            # count captures both arguments before any subsequent local store.
            step = self.snapshot(args[1]) if len(args) == 2 else self.wide(1)
            require(type(step) is Slot)
            return Counter(self.helper(_COPY, x), step)
        if kind == "next":
            require(len(args) == 1)
            return self.advance(args[0])
        if kind == "islice":
            require(2 <= len(args) <= 4 and type(args[0]) in (Counter, Producer))
            require(all(type(n) is int and 0 <= n <= 1000000 for n in args[1:]))
            require(len(args) < 4 or args[-1] > 0)
            return Slice(args[0], range(*args[1:]))
        if kind in ("sum", "list"):
            require(len(args) == 1 and type(args[0]) is Slice)
            return Sink(kind, args[0])
        require(isinstance(node.func, ast.Name) and node.func.id in self.functions)
        return self.call(self.functions[node.func.id], args)

    def snapshot(self, value):
        if type(value) is tuple:
            return tuple(self.snapshot(v) for v in value)
        return self.helper(_COPY, self.wide(value))

    def replace(self, target, value):
        if type(target) is tuple:
            require(type(value) is tuple and len(target) == len(value))
            for dst, item in zip(target, value):
                self.replace(dst, item)
        else:
            require(type(target) is Slot and type(value) is Slot)
            self.helper(_COPY, value, dest=target)

    def assign(self, target, value, env, *, persistent, inner=False):
        if isinstance(target, (ast.Tuple, ast.List)):
            require(type(value) is tuple and len(target.elts) == len(value))
            for dst, item in zip(target.elts, value):
                self.assign(dst, item, env, persistent=persistent, inner=inner)
            return
        require(isinstance(target, ast.Name) and self.private(target.id))
        name = target.id
        if persistent and name in env:
            self.replace(env[name], value)
        else:
            require(not inner)
            env[name] = value

    def statement(self, stmt, env, *, inner=False, setup=False):
        if isinstance(stmt, ast.While) and not inner and not stmt.orelse:
            test = stmt.test
            require(isinstance(test, ast.Compare) and len(test.ops) == 1 and type(test.ops[0]) in _CMP)
            head = len(self.rows)
            order = self.helper(_COMPARE, self.wide(self.expr(test.left, env)),
                                self.wide(self.expr(test.comparators[0], env)))
            done = self.emit(st._I_CMP_NEG[_CMP[type(test.ops[0])]], order, self.slot(0))
            for action in stmt.body:
                self.statement(action, env, inner=True)
            self.emit(st.ST_JMP, target=head)
            self.patch(done)
            return
        if isinstance(stmt, ast.AugAssign):
            target = stmt.target
            require(isinstance(target, ast.Name) and target.id in env)
            value = self.binary_value(stmt.op, env[target.id], self.expr(stmt.value, env))
        else:
            require(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1)
            target = stmt.targets[0]
            value = self.expr(stmt.value, env)
        if type(value) is Counter:
            require(setup and isinstance(target, ast.Name) and target.id not in env)
        else:
            value = self.snapshot(value)
        self.assign(target, value, env, persistent=True, inner=inner)

    def word_rows(self, stream, bounds, head, select, item, accumulator):
        """Prove an entire count pipeline fits signed slots before changing any row.

        Only the cursor and optional sum carry arithmetic state over the backedge.
        A failing proof leaves even the constants in their original wide form.
        """
        from .ir._ranges import arithmetic_range

        facts = {slot * 8: (value, value) for value, slot in self.constants.items()}
        output = []
        for i, row in enumerate(self.rows):
            if i == head:
                cursor = stream.cursor * 8
                low, high = facts[cursor]
                step, last = facts[stream.step * 8]
                require(low == high and step == last)
                other = low + (bounds.stop - 1) * step
                facts[cursor] = min(low, other), max(low, other)
            if i == select and accumulator is not None:
                # Every partial sum is bounded, including skipped observations.
                lo, hi = facts[item * 8]
                facts[accumulator * 8] = (min(0, lo) * (len(bounds) - 1),
                                          max(0, hi) * (len(bounds) - 1))
            op, a, b, dest, kind, target = row
            if op != st.ST_CALL_HELPER or kind == _APPEND:
                output.append(row)
                continue
            lo, hi = facts[a]
            if kind in (_FROM, _COPY, _NARROW):
                opcode = st.ST_MOV
            else:
                require(kind in _WORDS)
                name, opcode = _WORDS[kind]
                left, right = facts[b]
                require(kind != _FLOOR or not left <= 0 <= right)
                lo, hi = arithmetic_range(name, lo, hi, left, right)
            require(-(1 << 63) <= lo <= hi < 1 << 63)
            facts[dest] = lo, hi
            output.append([opcode, a, b, dest, 0, target])
        return output

    def check_work(self, bounds, head, select, tail, resume, end):
        # Inner loops have dynamic trip counts. The request guard still covers
        # them. For straight-line bodies count the actual disjoint regions.
        if any(row[0] == st.ST_JMP for row in self.rows[:end]):
            return

        def calls(start, stop):
            return sum(r[0] == st.ST_CALL_HELPER and _FROM <= r[4] <= _NARROW
                       for r in self.rows[start:stop])

        work = calls(0, head) + calls(end, None)
        work += bounds.stop * calls(head, select)
        work += len(bounds) * calls(select, tail)
        work += (bounds.stop - 1) * calls(resume, end)
        require(work <= _WIDE_CALL_LIMIT)

    def consume(self, sink):
        require(type(sink) is Sink)
        bounds = sink.source.bounds
        require(bounds and (sink.kind == "sum" or len(bounds) <= 65536))
        stream = sink.source.stream
        if type(stream) is Producer:
            fn = stream.function
            env = {name: self.snapshot(v) for name, v in stream.bindings.items()}
            loop = fn.body[-1]
            require(not loop.orelse and isinstance(loop.test, ast.Constant)
                    and type(loop.test.value) in (int, bool) and loop.test.value)
            for stmt in fn.body[int(ast.get_docstring(fn, clean=False) is not None):-1]:
                self.statement(stmt, env, setup=True)
            yields = [i for i, stmt in enumerate(loop.body) if isinstance(stmt, ast.Expr)
                      and isinstance(stmt.value, ast.Yield)]
            require(len(yields) == 1)
            position = yields[0]
        arrays = ()
        if sink.kind == "list":
            result = self.alloc()
            self.alloc()
            arrays = (int(result),)
        else:
            result = self.snapshot(0)
        index = self.copy(0)
        dense = bounds.start == 0 and bounds.step == 1
        if not dense:
            wanted = self.copy(bounds.start)
        head = len(self.rows)
        if type(stream) is Producer:
            for stmt in loop.body[:position]:
                self.statement(stmt, env)
            item = self.wide(self.expr(loop.body[position].value.value, env))
        else:
            item = self.wide(self.advance(stream))
        if not dense:
            skip = self.emit(st.ST_BR_INE, index, wanted)
        select = len(self.rows)
        if arrays:
            narrow = self.helper(_NARROW, item)
            self.emit(st.ST_CALL_HELPER, result, narrow, bits=_APPEND)
        else:
            total = self.helper(_ADD, result, item)
            self.helper(_COPY, total, dest=result)
        if not dense:
            self.emit(st.ST_IADD, wanted, self.slot(bounds.step), wanted)
            self.patch(skip)
        tail = len(self.rows)
        self.emit(st.ST_IADD, index, self.slot(1), index)
        done = self.emit(st.ST_BR_IEQ, index, self.slot(bounds.stop))
        resume = len(self.rows)
        if type(stream) is Producer:
            for stmt in loop.body[position+1:]:
                self.statement(stmt, env)
        end = len(self.rows)
        self.emit(st.ST_JMP, target=head)
        self.patch(done)
        if arrays:
            self.emit(st.ST_RET_NONE, bits=((st.T_I64_ARR_LOCAL, result, 0),))
        else:
            self.emit(st.ST_RET_I64, self.helper(_NARROW, result))
        # Constants must dominate every use, including zero-trip inner loops.
        prefix = [[st.ST_CALL_HELPER, src*8, 0, dst*8, _FROM, None]
                  for src, dst in self.wide_constants.values()]
        for row in self.rows:
            if row[5] is not None:
                row[5] += len(prefix)
        self.rows[:0] = prefix
        base = len(prefix)
        if type(stream) is Counter:
            try:
                self.rows = self.word_rows(stream, bounds, head + base, select + base,
                                           item, None if arrays else result)
            except Decline:
                pass
        self.check_work(bounds, head + base, select + base, tail + base, resume + base, end + base)
        params, size, rows, _ = self.finish_rows()
        return params, size, rows, arrays

    def program(self, tree):
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(len(body) >= 2 and "itertools" in sys.builtin_module_names)
        for stmt in body[:-1]:
            if isinstance(stmt, ast.Import):
                require(len(stmt.names) == 1 and stmt.names[0].name == "itertools")
                name = stmt.names[0].asname or "itertools"
                require(self.private(name))
                self.names[name] = "itertools"
            elif isinstance(stmt, ast.ImportFrom):
                require(stmt.module == "itertools" and not stmt.level)
                for alias in stmt.names:
                    name = alias.asname or alias.name
                    require(alias.name in ("count", "islice") and self.private(name))
                    self.names[name] = alias.name
            elif isinstance(stmt, ast.Assign):
                require(len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name))
                name = stmt.targets[0].id
                require(self.private(name))
                kind = self.member(stmt.value)
                if kind in ("count", "islice"):
                    self.names[name] = kind
                else:
                    number = self.literal(stmt.value)
                    require(type(number) is int)
                    self.numbers[name] = number
            else:
                require(isinstance(stmt, ast.FunctionDef) and plain(stmt) and not stmt.decorator_list
                        and self.private(stmt.name))
                self.functions[stmt.name] = stmt
        output = body[-1]
        require(isinstance(output, ast.Expr) and isinstance(output.value, ast.Call))
        call = output.value
        require(self.member(call.func) == "print" and not call.keywords and len(call.args) == 1)
        return self.consume(self.expr(call.args[0], {}))


def lower(tree, *, literal):
    try:
        return Integers(literal).program(tree)
    except Decline:
        return None
