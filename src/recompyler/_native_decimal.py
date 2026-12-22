"""Closed decimal expressions, recurrences and ordered range reductions.

Use the ordinary frame emitter and output sink. Decimal temporaries are
private to a request. Context flags may only accumulate, never be observed.
A producer with only local decimal state has the same result on every call
under the same context. Only that call can move out of an ordered fold.
"""
import ast

from . import _stencil_ops as st
from ._native_tree import literal_range, plain, walk
from ._stencil_frames import Compiler, Decline, require


_ROUND = ("ROUND_UP", "ROUND_DOWN", "ROUND_CEILING", "ROUND_FLOOR", "ROUND_HALF_UP",
          "ROUND_HALF_DOWN", "ROUND_HALF_EVEN", "ROUND_05UP")
_BINARY = {ast.Add: st.ST_DEC_ADD, ast.Sub: st.ST_DEC_SUB,
           ast.Mult: st.ST_DEC_MUL, ast.Div: st.ST_DEC_DIV}
# CPython BINARY_OP arguments for the frame compiler's checked integer path.
_INTEGER = {ast.Add: 0, ast.Sub: 10, ast.Mult: 5, ast.FloorDiv: 2, ast.Mod: 6}
_CMP = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.Gt: ">", ast.LtE: "<=", ast.GtE: ">="}


class DecimalCompiler(Compiler):
    def __init__(self, literal):
        super().__init__()
        self.literal = literal
        self.module = None
        self.imports = {}
        self.functions = {}
        self.reserved = {"print", "sum", "range"}
        self.lines = []
        self.precision = 28
        self.rounding = _ROUND.index("ROUND_HALF_EVEN")
        self.locals = {}
        self.constructors = set()
        self.integers = {}
        self.conversions = None
        self.work = 0

    def integer(self, node):
        value = self.literal(node)
        require(type(value) is int and -(1 << 63) <= value < 1 << 63)
        return value

    def member(self, node):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == self.module:
            return node.attr
        if isinstance(node, ast.Name):
            return self.imports.get(node.id)

    def helper(self, operation, x, y=0, dest=None):
        if operation != st.ST_DEC_CONTEXT:
            self.work += 1
        if dest is None:
            dest = self.alloc()
        self.emit(st.ST_CALL_HELPER, self.slot(x), self.slot(y), dest, operation)
        return dest

    def decimal(self, integer):
        # Integer expression results are single assignment within one loop
        # iteration. A repeated conversion can share its exact value there.
        slot = self.slot(integer)
        if self.conversions is None:
            return self.helper(st.ST_DEC_INT, slot)
        if slot not in self.conversions:
            self.conversions[slot] = self.helper(st.ST_DEC_INT, slot)
        return self.conversions[slot]

    def value(self, node):
        """Keep integer subexpressions exact until a Decimal operation needs them."""
        if type(self.literal(node)) is int:
            return st.T_I64, self.integer(node)
        if isinstance(node, ast.Name):
            if node.id in self.integers:
                return st.T_I64, self.integers[node.id]
            require(node.id in self.locals)
            return st.T_DECIMAL, self.locals[node.id]
        if isinstance(node, ast.Call):
            require(not node.keywords and len(node.args) == 1 and
                    (self.member(node.func) == "Decimal" or
                     isinstance(node.func, ast.Name) and node.func.id in self.constructors))
            return st.T_DECIMAL, self.decimal(self.integer_expr(node.args[0]))
        if isinstance(node, ast.BinOp):
            return self.arithmetic(node.op, node.left, node.right)
        raise Decline

    def integer_expr(self, node):
        kind, value = self.value(node)
        require(kind == st.T_I64)
        return value

    def expression(self, node):
        kind, value = self.value(node)
        require(kind == st.T_DECIMAL)
        return value

    def operand(self, node):
        kind, value = self.value(node)
        return self.decimal(value) if kind == st.T_I64 else value

    def arithmetic(self, op, left, right):
        lt, x = self.value(left)
        rt, y = self.value(right)
        if lt == rt == st.T_I64:
            require(type(op) in _INTEGER)
            return st.T_I64, self.binary(_INTEGER[type(op)], x, y)
        require(type(op) in _BINARY)
        if lt == st.T_I64:
            x = self.decimal(x)
        if rt == st.T_I64:
            y = self.decimal(y)
        return st.T_DECIMAL, self.helper(_BINARY[type(op)], x, y)

    def statement(self, node, *, loop=False):
        if isinstance(node, ast.For) and not loop and not node.orelse:
            def body():
                for stmt in node.body:
                    self.statement(stmt, loop=True)
            self.range_loop(node, body)
            return
        if isinstance(node, ast.While) and not loop and not node.orelse and self.conversions is None:
            test = node.test
            require(isinstance(test, ast.Compare) and len(test.ops) == 1 and type(test.ops[0]) in _CMP)
            head = len(self.rows)
            order = self.helper(st.ST_DEC_COMPARE, self.expression(test.left), self.operand(test.comparators[0]))
            done = self.emit(st._I_CMP_NEG[_CMP[type(test.ops[0])]], order, self.slot(0))
            for stmt in node.body:
                self.statement(stmt, loop=True)
            self.emit(st.ST_JMP, target=head)
            self.patch(done)
            return
        if isinstance(node, ast.AugAssign):
            require(isinstance(node.target, ast.Name) and node.target.id in self.locals)
            _, value = self.arithmetic(node.op, node.target, node.value)
            self.helper(st.ST_DEC_COPY, value, dest=self.locals[node.target.id])
            return
        require(isinstance(node, ast.Assign) and len(node.targets) == 1)
        target, rhs = node.targets[0], node.value
        if isinstance(target, ast.Name) and self.member(rhs) == "Decimal":
            require(not loop and target.id not in self.locals and target.id not in self.reserved
                    and target.id not in self.integers)
            self.constructors.add(target.id)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            require(isinstance(rhs, (ast.Tuple, ast.List)) and len(rhs.elts) == len(target.elts))
            targets, values = target.elts, rhs.elts
        else:
            targets, values = [target], [rhs]
        # Freeze every RHS before a parallel assignment can overwrite a source.
        ready = [self.helper(st.ST_DEC_COPY, self.expression(e)) for e in values]
        for name, value in zip(targets, ready):
            require(isinstance(name, ast.Name) and name.id not in self.reserved | self.constructors
                    and name.id not in self.integers)
            if name.id not in self.locals:
                require(not loop)
                self.locals[name.id] = value
            else:
                self.helper(st.ST_DEC_COPY, value, dest=self.locals[name.id])

    def producer(self, node):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in self.functions):
            return self.expression(node)
        fn = self.functions[node.func.id]
        params = [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]
        require(not node.keywords and len(node.args) == len(params) and self.reserved.isdisjoint(params))
        # Bind arguments in the caller, then close the callee's scope. A free
        # name in the function must never see the generator's private index.
        caller = self.integers
        self.integers = dict(zip(params, map(self.integer_expr, node.args)))
        require(isinstance(fn.body[-1], ast.Return))
        for stmt in fn.body[int(ast.get_docstring(fn, clean=False) is not None):-1]:
            self.statement(stmt)
        result = self.expression(fn.body[-1].value)
        self.integers = caller
        return result

    def span(self, node):
        span = literal_range(node, self.literal, minimum=-(1 << 63), maximum=(1 << 63) - 1)
        require(span is not None and span and len(span[:500001]) <= 500000)
        return span

    def range_loop(self, node, body, *, span=None, carried=()):
        """One checked loop for explicit updates and generator consumers."""
        require(self.conversions is None and isinstance(node.target, ast.Name))
        name = node.target.id
        require(name not in self.reserved | self.constructors and name not in self.locals
                and name not in self.integers)
        if span is None:
            span = self.span(node.iter)
        index = self.integers[name] = self.copy(span.start)
        start = len(self.rows)
        varying = {index, *carried, *self.locals.values()}
        self.conversions = {}
        body()
        self.conversions = None
        del self.integers[name]

        # The body is straight-line and private. Track dependencies at the
        # emitted slot level so the same proof covers inlined integer arguments,
        # conversions, compound decimal expressions and parallel assignments.
        # A repeated destination can carry state even if its first write looks
        # invariant. Never move its initialisation or a read across the backedge.
        body_rows = self.rows[start:]
        seen = set()
        for op, a, b, d, imm, target in body_rows:
            require(target is None and (op in st._PURE_BINARY or op == st.ST_CALL_HELPER))
            if d // 8 in seen:
                varying.add(d // 8)
            seen.add(d // 8)
        fixed, changing = [], []
        for row in body_rows:
            op, a, b, d, imm, target = row
            if a // 8 in varying or b // 8 in varying or d // 8 in varying:
                varying.add(d // 8)
                changing.append(row)
            else:
                fixed.append(row)
        self.work += (len(span) - 1) * sum(row[0] == st.ST_CALL_HELPER for row in changing)
        self.rows[start:] = fixed + changing
        # Compare with the final value before stepping. The next mathematical
        # index may exceed a signed word although every Python element fits.
        done = self.emit(st.ST_BR_IEQ, index, self.slot(span[-1]))
        self.emit(st.ST_IADD, index, self.slot(span.step), index)
        self.emit(st.ST_JMP, target=start + len(fixed))
        self.patch(done)

    def field(self, expr):
        self.locals.clear()
        self.constructors.clear()
        self.helper(st.ST_DEC_CONTEXT, self.precision, self.rounding)
        if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "sum"):
            return self.producer(expr)
        require(len(expr.args) == 1 and not expr.keywords and isinstance(expr.args[0], ast.GeneratorExp))
        gen = expr.args[0]
        require(len(gen.generators) == 1)
        clause = gen.generators[0]
        require(not clause.ifs and not clause.is_async and isinstance(clause.target, ast.Name))
        span = self.span(clause.iter)
        if any(isinstance(n, ast.Name) and n.id == clause.target.id for n in walk(gen.elt)):
            total = self.helper(st.ST_DEC_INT, 0)
            def accumulate():
                self.helper(st.ST_DEC_ADD, total, self.producer(gen.elt), total)
            self.range_loop(clause, accumulate, span=span, carried=(total,))
            return total
        count = len(span)
        value = self.producer(gen.elt)
        total = self.helper(st.ST_DEC_INT, 0)
        left = self.copy(count)
        head = len(self.rows)
        self.work += count - 1
        self.helper(st.ST_DEC_ADD, total, value, total)
        self.emit(st.ST_ISUB, left, self.slot(1), left)
        self.emit(st.ST_BR_IGT, left, self.slot(0), target=head)
        return total

    def driver(self, statements, loop_name=None, current=None):
        for stmt in statements:
            if isinstance(stmt, ast.FunctionDef) and loop_name is None:
                # Declaration is inert only after excluding defaults, annotations
                # and decorators. Expose the binding from this point onwards.
                require(plain(stmt) and not stmt.decorator_list and stmt.name not in self.reserved)
                self.functions[stmt.name] = stmt
                self.reserved.add(stmt.name)
            elif isinstance(stmt, ast.For) and loop_name is None:
                require(not stmt.orelse and isinstance(stmt.target, ast.Name) and stmt.target.id not in self.reserved)
                require(isinstance(stmt.iter, (ast.Tuple, ast.List)) and 0 < len(stmt.iter.elts) <= 12)
                for item in stmt.iter.elts:
                    self.driver(stmt.body, stmt.target.id, self.integer(item))
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target = stmt.targets[0]
                require(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Call)
                        and self.member(target.value.func) == "getcontext"
                        and not target.value.args and not target.value.keywords)
                if target.attr == "prec":
                    value = stmt.value
                    self.precision = (current if isinstance(value, ast.Name) and value.id == loop_name
                                      else self.integer(value))
                    require(1 <= self.precision <= 256)
                else:
                    mode = self.member(stmt.value)
                    require(target.attr == "rounding" and mode in _ROUND)
                    self.rounding = _ROUND.index(mode)
            else:
                require(isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call))
                call = stmt.value
                require(isinstance(call.func, ast.Name) and call.func.id == "print"
                        and len(call.args) == 1 and not call.keywords)
                if self.lines:
                    self.lines.append("\n")
                self.lines.append((st.T_DECIMAL, self.field(call.args[0]), 0))

    def program(self, tree):
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(body)
        provider = body[0]
        if isinstance(provider, ast.Import):
            require(len(provider.names) == 1 and provider.names[0].name == "decimal")
            self.module = provider.names[0].asname or "decimal"
            require(self.module not in self.reserved)
            self.reserved.add(self.module)
        else:
            require(isinstance(provider, ast.ImportFrom) and not provider.level and provider.module == "decimal")
            for alias in provider.names:
                name = alias.asname or alias.name
                require(alias.name in ("Decimal", "getcontext", *_ROUND) and name not in self.reserved)
                self.imports[name] = alias.name
                self.reserved.add(name)
        self.driver(body[1:])
        require(self.lines and self.work <= 1_000_000)  # native_decimal.h request budget
        self.emit(st.ST_RET_NONE, bits=tuple(self.lines))
        return self.finish_rows()


def lower(tree, *, literal):
    try:
        return DecimalCompiler(literal).program(tree)
    except Decline:
        return None
