"""Erase private integer sets into checked scalar expressions.

Set values may be rebound and passed to other closed functions, but their
identity and storage must never be observable. An order-sensitive loop
requires the exact order of a closed constructor. The scalar compiler
remains responsible for overflow, branches and recursion.
"""
import ast
import builtins

from ._native_tree import (Decline, clone, literal_range, numeric_expression,
                           plain, require, symbols, walk)


_INTEGER = int
_SET = frozenset
_SCALAR_OPS = (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.BitAnd,
               ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)
_SET_OPS = (ast.BitAnd, ast.BitOr, ast.BitXor, ast.Sub)
_METHODS = {"union": ast.BitOr, "intersection": ast.BitAnd,
            "difference": ast.Sub, "symmetric_difference": ast.BitXor}
_RELATIONS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _load(name):
    return ast.Name(name, ast.Load())


def _store(name, expr):
    return ast.Assign([ast.Name(name, ast.Store())], expr)


def _bit(index):
    # ST_ILSHIFT checks both the shift and signed representability. Values
    # outside 0..62 must replay, even in expressions that later discard bits.
    if isinstance(index, ast.Constant):
        require(0 <= index.value < 63)
        return ast.Constant(1 << index.value)
    return ast.BinOp(ast.Constant(1), ast.LShift(), index)


def _mask(items):
    bits = 0
    dynamic = []
    for item in items:
        bit = _bit(item)
        if isinstance(bit, ast.Constant):
            bits |= bit.value
        else:
            dynamic.append(bit)
    result = ast.Constant(bits) if bits or not dynamic else dynamic.pop(0)
    for bit in dynamic:
        result = ast.BinOp(result, ast.BitOr(), bit)
    return result


def _origins(tree):
    """Index single bindings in the original closed, positional program.

    Keys include the declaring scope. A second write or a second call
    makes that origin ambiguous, even when it is in another branch.
    """
    origins = {}
    params = {fn.name: [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]
              for fn in tree.body if isinstance(fn, ast.FunctionDef)}

    def bind(key, origin):
        origins[key] = origin if key not in origins else None

    for top in tree.body:
        scope = top.name if isinstance(top, ast.FunctionDef) else None
        for node in walk(top):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        bind((scope, target.id), (scope, node.value))
            elif isinstance(node, (ast.For, ast.AugAssign)) and isinstance(node.target, ast.Name):
                bind((scope, node.target.id), None)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                name = node.func.id
                for param, arg in zip(params.get(name, ()), node.args):
                    bind((name, param), (scope, arg))
    return origins


class Program:
    def __init__(self, tree, literal):
        self.tree = tree
        self.origins = None
        self.sequences = {}
        self.literal = literal
        self.names = symbols(tree, '_rp_bits_')
        self.functions = {}
        self.signatures = {}
        self.changed = False

    def call(self, name, kinds):
        fn = self.functions.get(name)
        require(fn is not None)
        params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
        require(len(kinds) == len(params))
        if name in self.signatures:
            require(self.signatures[name] == kinds)
            return
        # Record the signature first. A recursive call must preserve every
        # argument representation. Only integer returns cross a call boundary.
        self.signatures[name] = kinds
        fn.body = self.body(name, dict(zip(params, kinds)), fn.body)
        require(isinstance(fn.body[-1], ast.Return))

    def body(self, scope, env, statements):
        sequences = self.sequences[scope] = {}
        result = Body(self, env, scope).suite(statements)
        # Each sequence is a read-only constant, private to this frame.
        # Materialize it once, even for nested loops or repeated iterations.
        prefix = [_store(name, ast.List([ast.Constant(x) for x in items], ast.Load()))
                  for items, name in sequences.items()]
        return prefix + result

    def order(self, scope, node):
        # The regular value proof must still validate every use, signature
        # and binding. Recover iteration order only for a closed constructor.
        if isinstance(node, ast.Name) and self.origins is None:
            self.origins = _origins(self.tree)
        sequences = self.sequences[scope]
        seen = set()
        while isinstance(node, ast.Name):
            key = scope, node.id
            origin = self.origins.get(key)
            require(origin is not None and key not in seen)
            seen.add(key)
            scope, node = origin
        require(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("set", "frozenset") and len(node.args) == 1
                and not node.keywords)
        source = node.args[0]
        if isinstance(source, (ast.List, ast.Tuple)):
            require(len(source.elts) <= 63)
            values = [self.literal(item) for item in source.elts]
            require(all(type(x) is int and 0 <= x < 63 for x in values))
            if isinstance(source, ast.Tuple):
                values = tuple(values)
        else:
            values = literal_range(source, self.literal, minimum=-63, maximum=63)
            require(values is not None and all(0 <= x < 63 for x in values))
        # Identical constructor, input kind and insertion history on the
        # target interpreter. Never infer table order from the final mask.
        items = tuple(set(values) if node.func.id == "set" else frozenset(values))
        require(items)
        if items not in sequences:
            sequences[items] = next(self.names)
        return _load(sequences[items])

    def lower(self, tree):
        body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
        require(body and isinstance(body[-1], ast.Expr))
        output = body[-1].value
        require(isinstance(output, ast.Call) and isinstance(output.func, ast.Name)
                and output.func.id == 'print' and not output.keywords and len(output.args) == 1)
        statements = []
        for stmt in body[:-1]:
            if isinstance(stmt, ast.FunctionDef):
                require(not statements and plain(stmt) and not stmt.decorator_list
                        and stmt.name not in self.functions and stmt.name not in vars(builtins)
                        and not stmt.name.startswith('__'))
                self.functions[stmt.name] = stmt
            else:
                statements.append(stmt)
        for node in walk(tree):
            if isinstance(node, ast.arg) or isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                name = node.arg if isinstance(node, ast.arg) else node.id
                require(name not in vars(builtins) and name not in self.functions
                        and not name.startswith('__'))
        entry = next(self.names)
        wrapper = ast.parse('def run(): pass').body[0]
        wrapper.name = entry
        wrapper.body = self.body(None, {}, [*statements, ast.Return(output.args[0])])
        require(self.changed and self.signatures.keys() == self.functions.keys())
        output.args = [ast.Call(_load(entry), [], [])]
        tree.body = [*self.functions.values(), wrapper, body[-1]]
        return ast.fix_missing_locations(tree)


class Body:
    def __init__(self, program, env, scope=None):
        self.program = program
        self.scope = scope
        self.env = env
        self.out = []

    def save(self, expr):
        name = next(self.program.names)
        self.out.append(_store(name, expr))
        return _load(name)

    def count(self, expr):
        # Each byte holds at most eight bits after the three parallel sums.
        # 256 == 1 (mod 255), and the total is smaller than 255.
        if isinstance(expr, ast.Constant):
            return ast.Constant(expr.value.bit_count())
        a = expr if isinstance(expr, ast.Name) else self.save(expr)

        def half(x, n, mask):
            return ast.BinOp(ast.BinOp(x, ast.RShift(), ast.Constant(n)), ast.BitAnd(), ast.Constant(mask))

        b = self.save(ast.BinOp(a, ast.Sub(), half(a, 1, 0x5555555555555555)))
        c = self.save(ast.BinOp(ast.BinOp(b, ast.BitAnd(), ast.Constant(0x3333333333333333)),
                                ast.Add(), half(b, 2, 0x3333333333333333)))
        d = ast.BinOp(c, ast.Add(), ast.BinOp(c, ast.RShift(), ast.Constant(4)))
        return ast.BinOp(ast.BinOp(d, ast.BitAnd(), ast.Constant(0x0f0f0f0f0f0f0f0f)),
                         ast.Mod(), ast.Constant(255))

    def expect(self, node, kind):
        expr, actual = self.expr(node)
        require(kind is actual)
        return expr

    def make_set(self, source):
        self.program.changed = True
        if source is None:
            return ast.Constant(0)
        if isinstance(source, (ast.Set, ast.List, ast.Tuple)):
            require(len(source.elts) <= 63)
            return _mask(self.expect(item, _INTEGER) for item in source.elts)
        bounds = literal_range(source, self.program.literal, minimum=-63, maximum=63)
        if bounds is not None:
            return _mask(ast.Constant(i) for i in bounds)
        return self.expect(source, _SET)

    def expr(self, node):
        value = self.program.literal(node)
        if type(value) is int:
            require(-(1 << 63) <= value < 1 << 63)
            return ast.Constant(value), _INTEGER
        if isinstance(node, ast.Name):
            require(node.id in self.env)
            return node, self.env[node.id]
        if isinstance(node, ast.Set):
            return self.make_set(node), _SET
        if isinstance(node, ast.BinOp):
            a, kind = self.expr(node.left)
            b = self.expect(node.right, kind)
            require(isinstance(node.op, _SET_OPS if kind is _SET else _SCALAR_OPS))
            if kind is _SET and isinstance(node.op, ast.Sub):
                return ast.BinOp(a, ast.BitAnd(), ast.UnaryOp(ast.Invert(), b)), kind
            return ast.BinOp(a, node.op, b), kind
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.Invert)):
            return ast.UnaryOp(node.op, self.expect(node.operand, _INTEGER)), _INTEGER
        require(isinstance(node, ast.Call) and not node.keywords)
        if isinstance(node.func, ast.Attribute):
            op = _METHODS.get(node.func.attr)
            require(op is not None and len(node.args) == 1)
            left, right = node.func.value, node.args[0]
            # Method forms accept arbitrary iterables. Restrict both operands
            # to exact sets before using the same rule as the operator form.
            return self.expect(ast.BinOp(left, op(), right), _SET), _SET
        require(isinstance(node.func, ast.Name))
        name = node.func.id
        if name in ('set', 'frozenset'):
            require(len(node.args) <= 1)
            return self.make_set(node.args[0] if node.args else None), _SET
        if name == 'len':
            require(len(node.args) == 1)
            return self.count(self.expect(node.args[0], _SET)), _INTEGER
        values = [self.expr(a) for a in node.args]
        self.program.call(name, tuple(kind for _, kind in values))
        return ast.Call(node.func, [v for v, _ in values], []), _INTEGER

    def test(self, node):
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return ast.UnaryOp(node.op, self.test(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if method in ("issubset", "issuperset", "isdisjoint"):
                require(len(node.args) == 1 and not node.keywords)
                a = self.expect(node.func.value, _SET)
                b = self.expect(node.args[0], _SET)
                if method == "isdisjoint":
                    return ast.Compare(ast.BinOp(a, ast.BitAnd(), b), [ast.Eq()], [ast.Constant(0)])
                return self.subset(a, b) if method == "issubset" else self.subset(b, a)
        if not isinstance(node, ast.Compare):
            return self.expr(node)[0]
        require(len(node.ops) == 1)
        op = node.ops[0]
        a, kind = self.expr(node.left)
        if isinstance(op, (ast.In, ast.NotIn)):
            require(kind is _INTEGER)
            b = self.expect(node.comparators[0], _SET)
            rel = ast.Eq() if isinstance(op, ast.NotIn) else ast.NotEq()
            return ast.Compare(ast.BinOp(_bit(a), ast.BitAnd(), b), [rel], [ast.Constant(0)])
        require(isinstance(op, _RELATIONS))
        b = self.expect(node.comparators[0], kind)
        if kind is _INTEGER or isinstance(op, (ast.Eq, ast.NotEq)):
            return ast.Compare(a, [op], [b])
        if isinstance(op, (ast.Gt, ast.GtE)):
            a, b = b, a
        return self.subset(a, b, strict=isinstance(op, (ast.Lt, ast.Gt)))

    def subset(self, a, b, strict=False):
        if strict:
            a, b = self.save(a), self.save(b)
        missing = ast.BinOp(a, ast.BitAnd(), ast.UnaryOp(ast.Invert(), b))
        subset = ast.Compare(missing, [ast.Eq()], [ast.Constant(0)])
        if not strict:
            return subset
        return ast.BoolOp(ast.And(), [subset, ast.Compare(a, [ast.NotEq()], [b])])

    def loop(self, stmt):
        require(not stmt.orelse and isinstance(stmt.target, ast.Name))
        name = stmt.target.id
        require(name not in self.env)
        local = Body(self.program, {**self.env, name: _INTEGER}, self.scope)
        it = stmt.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'range':
            require(not it.keywords and 1 <= len(it.args) <= 3)
            args = [self.expect(n, _INTEGER) for n in it.args]
            self.out.append(ast.For(stmt.target, ast.Call(it.func, args, []), local.suite(stmt.body), []))
            return
        # Only independent integer sums may use bit order. Other loops
        # require the original table order, including collision history.
        add = stmt.body[0]
        mask = self.expect(it, _SET)
        if not (len(stmt.body) == 1 and isinstance(add, ast.AugAssign)
                and isinstance(add.op, ast.Add) and isinstance(add.target, ast.Name)
                and self.env.get(add.target.id) is _INTEGER
                and numeric_expression(add.value, local.env.keys() - {add.target.id})):
            ordered = self.program.order(self.scope, it)
            self.out.append(ast.For(stmt.target, ordered, local.suite(stmt.body), []))
            return
        remaining = self.save(mask)
        self.out.append(_store(name, ast.Constant(0)))
        test = ast.BinOp(remaining, ast.BitAnd(), ast.Constant(1))
        steps = [ast.If(test, local.suite([add]), []),
                 _store(remaining.id, ast.BinOp(remaining, ast.RShift(), ast.Constant(1))),
                 _store(name, ast.BinOp(_load(name), ast.Add(), ast.Constant(1)))]
        self.out.append(ast.While(remaining, steps, []))

    def suite(self, statements):
        for stmt in statements:
            if isinstance(stmt, ast.Assign):
                require(len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name))
                name = stmt.targets[0].id
                expr, kind = self.expr(stmt.value)
                require(self.env.setdefault(name, kind) is kind)
                self.out.append(_store(name, expr))
            elif isinstance(stmt, ast.AugAssign):
                require(isinstance(stmt.target, ast.Name) and self.env.get(stmt.target.id) is _INTEGER
                        and isinstance(stmt.op, _SCALAR_OPS))
                self.out.append(ast.AugAssign(stmt.target, stmt.op, self.expect(stmt.value, _INTEGER)))
            elif isinstance(stmt, ast.If):
                test = self.test(stmt.test)
                yes = Body(self.program, self.env.copy(), self.scope).suite(stmt.body)
                no = Body(self.program, self.env.copy(), self.scope).suite(stmt.orelse)
                self.out.append(ast.If(test, yes, no))
            elif isinstance(stmt, ast.For):
                self.loop(stmt)
            elif isinstance(stmt, ast.Return):
                self.out.append(ast.Return(self.expect(stmt.value, _INTEGER)))
            else:
                raise Decline
        return self.out


def normalize(tree, *, literal):
    # Bound speculative work before cloning an unsupported program.
    if any(i >= 4096 for i, _ in enumerate(walk(tree))):
        return None
    try:
        return Program(tree, literal).lower(clone(tree))
    except (Decline, RecursionError):
        return None
