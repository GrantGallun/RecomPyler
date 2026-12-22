"""Lower private reference comparisons to integer operations in closed scans.

No Python address enters a plan. Tags model aliasing only while all consumers
are known. Iteration, indexing, arithmetic and output use the ordinary compiler.
"""
import ast
import builtins

from ._native_tree import application_body, assigned_name, clone, plain, positional_call, symbols, walk
from . import _native_reference_shapes as shapes
from ._native_reference_shapes import Block as _Block


# Bound even the original, unobserved constructions before dropping them.
_MAX_EXTENT = 1 << 20
_SMALL_INTS = range(-5, 257)
# A real index must remain usable even when its object identity is
# uncertain. Reserve every possible in-bounds index before issuing tags.
_INTEGERS = range(-_MAX_EXTENT, _MAX_EXTENT)
_NONE, _TRUE, _FALSE = (-_MAX_EXTENT - i for i in (1, 2, 3))


def _require(condition):
    if not condition:
        raise ValueError("unproven reference flow")


def _local(name):
    return name and not name.startswith("__") and name not in vars(builtins)


class _Setup:
    def __init__(self, literal):
        self.literal = literal
        self.values = {}
        self.literals = {}
        self.integers = {}
        self.ambiguous = set()
        self.serial = _FALSE
        self.extent = 0

    def fresh(self):
        self.serial -= 1
        return self.serial

    def atom(self, node):
        match node:
            case ast.Name(id=name):
                tag = self.values.get(name)
                _require(type(tag) is int)
                return tag
            case ast.List(elts=[]) | ast.Dict(keys=[]) | ast.Call(func=ast.Name(id="object"), args=[], keywords=[]):
                return self.fresh()
            case ast.Constant(value=None):
                return _NONE
            case ast.Constant(value=True):
                return _TRUE
            case ast.Constant(value=False):
                return _FALSE
            case ast.Constant(value=value) if type(value) in (str, bytes):
                pass
            case ast.BinOp(left=base, op=ast.Pow(), right=exponent):
                # Constant expressions only. Bound the work before computing
                # the power, even for an unobserved private construction.
                a, b = self.literal(base), self.literal(exponent)
                _require(type(a) is int and type(b) is int and 0 <= b <= 96
                         and a.bit_length() * b <= 192)
                value = a ** b
            case _:
                value = self.literal(node)
                _require(type(value) in (int, float))
        # The target CPython runtime shares its small integer singletons.
        if type(value) is int and value in _SMALL_INTS:
            return value
        # Preserve bounded integer payloads. Other tags carry identity only.
        # Bindings and repetition preserve one origin. Distinct sites with
        # the same typed value may be pooled, so refuse overlapping tests.
        key = type(value), value
        if key in self.literals:
            self.ambiguous.add(self.literals[key])
        else:
            self.literals[key] = value if type(value) is int and value in _INTEGERS else self.fresh()
        tag = self.literals[key]
        if type(value) is int and tag not in _INTEGERS:
            self.integers[tag] = value
        return tag

    def bind(self, name, node):
        _require(_local(name) and name not in self.values)
        uniform = shapes.uniform(node, self, _MAX_EXTENT)
        if uniform is not None:
            self.extent += uniform.size
            _require(self.extent <= _MAX_EXTENT)
            self.values[name] = uniform
            return
        count = 1
        repeated = isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult)
        if repeated:
            seq, times = node.left, node.right
            if not isinstance(seq, (ast.List, ast.Tuple, ast.ListComp)):
                seq, times = times, seq
            count = self.literal(times)
            _require((isinstance(seq, ast.ListComp) or isinstance(seq, (ast.List, ast.Tuple)) and seq.elts)
                     and type(count) is int and 0 < count <= _MAX_EXTENT)
            node = seq
        if isinstance(node, ast.ListComp):
            result = shapes.comprehension(node, self, _local, _MAX_EXTENT)
            if isinstance(result, _Block):
                result = _Block(result.fields, result.count * count, result.path)
                self.extent += result.extent
            else:
                _require(not repeated)
                self.extent += result.size
            _require(self.extent <= _MAX_EXTENT)
            self.values[name] = result
        elif isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            self.extent += len(node.elts) * count
            _require(self.extent <= _MAX_EXTENT)
            self.values[name] = _Block(tuple(map(self.atom, node.elts)), count)
        elif isinstance(node, ast.Dict) and node.keys:
            table = {}
            for key, value in zip(node.keys, node.values):
                _require(isinstance(key, ast.Constant) and type(key.value) is str)
                tag = self.atom(key)
                _require(tag not in table)
                table[tag] = self.atom(value)
            self.values[name] = table
        else:
            self.values[name] = self.atom(node)

    @staticmethod
    def encode(value):
        if isinstance(value, _Block):
            items = ast.List(elts=list(map(ast.Constant, value.fields)), ctx=ast.Load())
            if value.count == 1:
                return items
            return ast.BinOp(left=items, op=ast.Mult(), right=ast.Constant(value.count))
        if isinstance(value, dict):
            return ast.Dict(keys=list(map(ast.Constant, value)), values=list(map(ast.Constant, value.values())))
        if isinstance(value, shapes.UniformMap):
            return ast.Constant(value.value)
        _require(type(value) is int)
        return ast.Constant(value)


def _domain(value):
    return frozenset([value]) if type(value) is int else value


class _Scan:
    def __init__(self, setup):
        self.setup = setup
        self.locals = {}
        self.columns = {}
        self.scalar = {}
        self.buffers = {}
        self.projections = {}
        self.wide = None

    def bind(self, target, source):
        if isinstance(source, ast.Name):
            names, sources = [target], [source]
        else:
            _require(isinstance(source, ast.Call) and not source.keywords
                     and isinstance(source.func, ast.Name) and source.func.id == "zip"
                     and isinstance(target, (ast.Tuple, ast.List)))
            names, sources = target.elts, source.args
        _require(names and len(names) == len(sources))
        self.iterators = sources
        for var, expr in zip(names, sources):
            _require(isinstance(var, ast.Name) and _local(var.id) and var.id not in self.locals
                     and isinstance(expr, ast.Name))
            block = self.locals.get(expr.id)
            _require(isinstance(block, _Block))
            if block.path:
                self.locals[var.id] = shapes.Element(block)
            else:
                self.columns[var.id] = block.fields
                self.locals[var.id] = frozenset(block.fields)

    def projection(self, expr, scope):
        # A path must be consumed in full. An element and its payload
        # never share an identity. Keep outer indexing for checked reads.
        root, steps = expr, []
        while isinstance(root, (ast.Attribute, ast.Subscript)):
            steps.append(root)
            root = root.value
        _require(isinstance(root, ast.Name))
        base = scope.get(root.id)
        if isinstance(base, shapes.Element):
            block, access = base.block, root
        elif isinstance(base, _Block):
            block, access = base, steps.pop()
            _require(isinstance(access, ast.Subscript))
            index = access.slice
            if isinstance(index, ast.Name):
                keys = scope.get(index.id)
                _require(isinstance(keys, frozenset) and all(k in _INTEGERS for k in keys))
            else:
                _require(type(self.setup.literal(index)) is int)
        else:
            raise ValueError("unknown projected owner")
        _require(len(steps) == len(block.path))
        for step, field in zip(reversed(steps), block.path):
            if isinstance(step, ast.Attribute):
                _require(step.attr == field)
            else:
                key = self.setup.literal(step.slice)
                _require(field == 0 and type(key) is int and key in (-1, 0))
        if access is not expr:
            self.projections[expr] = access
        return frozenset(block.fields)

    def read(self, expr, scope):
        match expr:
            case ast.Name(id=name) if name in scope:
                return scope[name]
            case ast.Subscript(value=ast.Name(id=name), slice=index) if isinstance(
                    scope.get(name), (dict, shapes.UniformMap)):
                base = scope[name]
                keys = self.read(index, scope)
                _require(isinstance(keys, frozenset))
                if isinstance(base, shapes.UniformMap):
                    # A name has no side effects. A missing key, even a
                    # negative one, must still raise through Python.
                    _require(isinstance(index, ast.Name) and all(0 <= k < base.size for k in keys))
                    self.projections[expr] = expr.value
                    return frozenset([base.value])
                _require(keys <= base.keys())
                return frozenset(base[k] for k in keys)
            case ast.Attribute() | ast.Subscript():
                return self.projection(expr, scope)
            case ast.Constant(value=None | True | False):
                value = self.setup.atom(expr)
                expr.value = value
                return frozenset([value])
        raise ValueError("unknown reference operand")

    def identity(self, expr, scope, *, branches=False):
        _require(isinstance(expr, ast.Compare) and len(expr.ops) == 1
                 and isinstance(expr.ops[0], (ast.Is, ast.IsNot)))
        left, right = expr.left, expr.comparators[0]
        a, b = self.read(left, scope), self.read(right, scope)
        _require(isinstance(a, frozenset) and isinstance(b, frozenset)
                 and not (a & b & self.setup.ambiguous))
        equal = isinstance(expr.ops[0], ast.Is)
        expr.ops = [ast.Eq() if equal else ast.NotEq()]
        if not branches:
            return
        # Aligned columns retain the same phase under zip, including
        # unequal repeat counts. Use this only to prove operand types.
        if len(a) == 1 and isinstance(right, ast.Name) and right.id in self.columns:
            left, b = right, a
        if isinstance(left, ast.Name) and left.id in self.columns and len(b) == 1:
            fields = self.columns[left.id]
            yes, no = dict(scope), dict(scope)
            for name, values in self.columns.items():
                if len(fields) == len(values):
                    yes[name] = frozenset(v for k, v in zip(fields, values) if (k in b) == equal)
                    no[name] = frozenset(v for k, v in zip(fields, values) if (k in b) != equal)
            return yes, no
        return scope, scope

    def update(self, stmt, scope):
        match stmt:
            case ast.AugAssign(target=ast.Name(id=name), op=ast.Add(), value=value) if self.scalar.get(name) is int:
                if isinstance(value, ast.Compare):
                    self.identity(value, scope)
                elif type(self.setup.literal(value)) is not int:
                    possible = self.read(value, scope)
                    _require(isinstance(possible, frozenset))
                    if any(v not in _INTEGERS for v in possible):
                        _require(self.wide is None and isinstance(value, ast.Name)
                                 and value.id in self.columns
                                 and all(v in _INTEGERS or v in self.setup.integers for v in possible))
                        self.wide = stmt, value.id, possible
            case ast.Assign(targets=[ast.Name(id=name)], value=value) if name in self.scalar:
                possible = self.read(value, scope)
                _require(isinstance(self.scalar[name], frozenset) and isinstance(possible, frozenset))
                self.scalar[name] |= possible
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="append"),
                                         args=[value], keywords=[])) if name in self.buffers:
                possible = self.read(value, scope)
                _require(isinstance(possible, frozenset))
                self.buffers[name].update(possible)
            case _:
                raise ValueError("observable reference update")

    def function(self, fn, args):
        params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
        _require(all(map(_local, params)) and len(set(params)) == len(params))
        self.locals = dict(zip(params, args))
        match fn.body:
            case [ast.Return(value=ast.ListComp(elt=item, generators=[ast.comprehension(
                    target=target, iter=source, ifs=tests, is_async=0)]))]:
                self.bind(target, source)
                for test in tests:
                    self.identity(test, self.locals)
                possible = self.read(item, self.locals)
                _require(isinstance(possible, frozenset))
                # The caller must still prove that only the length and
                # individual leaves are observed. In that case a one-to-one
                # projection can reuse the tag column, even for nested paths.
                leaf = self.projections.get(item, item)
                if (not tests and isinstance(source, ast.Name) and isinstance(target, ast.Name)
                        and isinstance(leaf, ast.Name) and leaf.id == target.id):
                    fn.body[0].value = source
                return _Block(possible)
            case [*init, ast.For(target=target, iter=source, body=steps, orelse=[]),
                  ast.Return(value=ast.Name(id=result))]:
                self.bind(target, source)
            case _:
                raise ValueError("unknown reference consumer")
        for stmt in init:
            name = assigned_name(stmt)
            _require(_local(name) and name not in self.locals and name not in self.scalar
                     and name not in self.buffers)
            if isinstance(stmt.value, ast.List) and not stmt.value.elts:
                self.buffers[name] = set()
            elif type(self.setup.literal(stmt.value)) is int:
                self.scalar[name] = int
            else:
                # Only incoming parameters exist before the first iteration.
                _require(isinstance(stmt.value, ast.Name) and stmt.value.id in params)
                value = self.locals[stmt.value.id]
                _require(isinstance(value, frozenset))
                self.scalar[name] = value
        for stmt in steps:
            if isinstance(stmt, ast.If):
                yes, no = self.identity(stmt.test, self.locals, branches=True)
                for update in stmt.body:
                    self.update(update, yes)
                for update in stmt.orelse:
                    self.update(update, no)
            else:
                self.update(stmt, self.locals)
        if result in self.buffers:
            return _Block(self.buffers[result])
        _require(result in self.scalar)
        return self.scalar[result]

    def observe(self, node, scope):
        match node:
            case ast.Name(id=name) if scope.get(name) is int:
                return
            case ast.Compare():
                self.identity(node, scope)
            case ast.Tuple(elts=fields):
                for field in fields:
                    self.observe(field, scope)
            case ast.Call(func=ast.Name(id="len"), args=[ast.Name(id=name)], keywords=[]):
                _require(isinstance(scope.get(name), _Block))
            case _:
                raise ValueError("reference escapes")


def _wide_sum(scan, fn, call, result, value, copies, periods, fresh):
    """Keep identity comparisons on tags and arithmetic on exact payloads."""
    from . import _native_wide as wide

    update, item, possible = scan.wide
    _require(len(fn.body) == 3 and isinstance(value, ast.Name) and value.id == result)
    seed, loop, ret = fn.body
    _require(isinstance(loop, ast.For) and assigned_name(seed) == update.target.id == ret.value.id
             and sum(isinstance(n, ast.AugAssign) for n in walk(loop)) == 1)
    initial = scan.setup.literal(seed.value)
    _require(type(initial) is int)
    # The shortened iteration still needs exactly one matching pair of
    # payloads per lane. Inactive lanes can contain arbitrary opaque tags.
    targets = [loop.target] if isinstance(loop.target, ast.Name) else list(loop.target.elts)
    sources = list(scan.iterators)
    _require(len(sources) <= 2)
    stream = sources[next(i for i, t in enumerate(targets) if t.id == item)]
    params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    block = scan.setup.values[call.args[params.index(stream.id)].id]
    limbs = [wide.split(scan.setup.integers.get(tag, tag)) if tag in possible else (0, 0)
             for tag in block.fields]
    for name, fields in zip((".hi", ".lo"), zip(*limbs), strict=True):
        binding = next(fresh)
        scan.setup.values[binding] = _Block(fields, block.count)
        fn.args.args.append(ast.arg(arg=binding))
        call.args.append(ast.Name(id=binding, ctx=ast.Load()))
        sources.append(ast.Name(id=binding, ctx=ast.Load()))
        targets.append(ast.Name(id=name, ctx=ast.Store()))
    loop.target = ast.Tuple(elts=targets, ctx=ast.Store())
    loop.iter = ast.Call(func=ast.Name(id="zip", ctx=ast.Load()), args=sources, keywords=[])
    scan.projections[update] = wide.add(ast.Name(id=".hi", ctx=ast.Load()),
                                        ast.Name(id=".lo", ctx=ast.Load()))
    tail = []
    if periods > 1:
        tail = wide.scale(ast.Constant(periods))
        if initial:
            tail += wide.add(*map(ast.Constant, wide.split(initial)))
    fn.body = [*wide.start(initial if periods == 1 else 0), loop, *tail, wide.finish()]
    return wide.output(ast.Name(id=result, ctx=ast.Load()), copies)


def _name_direct_result(tree, body, consumer):
    """Give a directly printed or appended call the same private binding."""
    call = consumer.args[0]
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id != "len":
        result = next(symbols(tree, "_observed"))
        body.insert(-1, ast.Assign(targets=[ast.Name(id=result, ctx=ast.Store())], value=call))
        consumer.args[0] = ast.Name(id=result, ctx=ast.Load())


def _lower(tree, literal, record_layout):
    body = application_body(tree.body)
    count = None
    match body:
        case [*_, ast.For(body=[ast.Expr(value=ast.Call(func=ast.Attribute(attr="append"),
                                                         args=[_]) as emit)]) as loop, ast.Expr()]:
            _name_direct_result(tree, loop.body, emit)
        case [*_, ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[_]) as emit)]:
            _name_direct_result(tree, body, emit)
    # No loop-dependent inputs, writes to inputs or escaping results. A
    # positive trip count guarantees the first call would have happened.
    match body:
        case [*prefix, ast.Assign(targets=[ast.Name(id=output)], value=ast.List(elts=[])) as init,
              ast.For(target=ast.Name(id=index), orelse=[],
                      iter=ast.Call(func=ast.Name(id="range"), args=[bound], keywords=[]),
                      body=[ast.Assign(targets=[ast.Name(id=result)], value=ast.Call() as call) as run,
                            ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=owner), attr="append"),
                                                    args=[value], keywords=[])) as emit]) as loop,
              ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[ast.Name(id=final)], keywords=[])) as end]:
            count = literal(bound)
            _require(owner == output == final and type(count) is int and 0 < count <= _MAX_EXTENT)
            loop.body = [emit]
            suffix = [init, run, loop, end]
            reserved = [output, index, result]
        case [*prefix, ast.Assign(targets=[ast.Name(id=result)], value=ast.Call() as call) as run,
              ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[value], keywords=[])) as end]:
            suffix = [run, end]
            reserved = [result]
        case _:
            return

    setup = _Setup(literal)
    fn = None
    for stmt in prefix:
        if isinstance(stmt, ast.FunctionDef):
            _require(fn is None and not stmt.decorator_list and plain(stmt))
            fn = stmt
        elif isinstance(stmt, ast.ClassDef):
            _require(_local(stmt.name) and stmt.name not in setup.values)
            setup.values[stmt.name] = shapes.record(stmt, record_layout)
        else:
            name = assigned_name(stmt)
            _require(name)
            setup.bind(name, stmt.value)
    _require(fn and isinstance(call.func, ast.Name) and call.func.id == fn.name
             and positional_call(call, fn.args))
    reserved.append(fn.name)
    _require(all(map(_local, reserved)) and len(set(reserved)) == len(reserved)
             and set(reserved).isdisjoint(setup.values))
    # Treat an inline private list exactly like a named initializer.
    fresh = symbols(tree, "_input")
    for i, arg in enumerate(call.args):
        if isinstance(arg, (ast.List, ast.Tuple)):
            name = next(fresh)
            setup.bind(name, arg)
            call.args[i] = ast.Name(id=name, ctx=ast.Load())
    _require(all(isinstance(arg, ast.Name) and arg.id in setup.values for arg in call.args))
    scope = {name: _domain(v) for name, v in setup.values.items()}
    scan = _Scan(setup)
    scope[result] = scan.function(fn, [scope[arg.id] for arg in call.args])
    scan.observe(value, scope)
    periods = shapes.compact(scan, fn, call, result, value, scope, fresh)
    if scan.wide:
        end.value.args[0] = _wide_sum(scan, fn, call, result, value, count, periods, fresh)
        suffix = [run, end]

    # Every initializer has been checked, even if its value is dead.
    # References already have their final tags, so no assignment depends
    # on another initializer or exposes a projected reference to Python.
    used = {n.id for stmt in suffix for n in walk(stmt) if isinstance(n, ast.Name)}
    inputs = [ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=setup.encode(v))
              for name, v in setup.values.items() if name in used]
    tree.body = [fn, *inputs, *suffix]
    if scan.projections:
        tree = clone(tree, replacements=scan.projections)
    return ast.fix_missing_locations(tree)


def normalize(tree, *, literal, record_layout=None):
    try:
        return _lower(clone(tree), literal, record_layout)
    except ValueError:
        return None

