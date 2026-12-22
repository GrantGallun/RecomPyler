"""Prove read-only projections of closed, single-field record constructions."""
import ast
from math import gcd

from ._native_tree import assigned_name, plain, walk


def _require(condition):
    if not condition:
        raise ValueError("unproven record projection")


class Block:
    """One period of leaf identities and the path from an element to its leaf."""

    def __init__(self, fields, count=1, path=()):
        self.fields = fields
        self.count = count
        self.path = path

    @property
    def extent(self):
        return len(self.fields) * self.count

    def window(self, span):
        # Never expand the repeated input. A partial final period can be
        # represented directly when the whole window is small.
        n = len(span)
        _require(n > 0)
        width = len(self.fields)
        period = width // gcd(width, span.step)
        if n % period:
            _require(n <= 256)
            period = n
        fields = tuple(self.fields[i % width] for i in span[:period])
        return Block(fields, n // period, self.path)


class Element:
    """A loop target whose identity is unavailable until all fields are read."""

    def __init__(self, block):
        self.block = block


def _period_reads(expr, name, scope, literal, count, width=None):
    """Retarget checked leaf reads to one period, or keep the full sequence."""
    edits = {}
    covered = set()
    # Even a filtered period either has at least one survivor or has
    # none. An empty result traps on the native read or remainder and
    # replays the original Python subscript before anything is printed.
    bound = count * (width or 1)
    for node in walk(expr):
        match node:
            case ast.Call(func=ast.Name(id="len"), args=[ast.Name(id=base) as arg]) if base == name:
                covered.add(arg)
                length = ast.Call(func=node.func, args=[arg], keywords=[])
                edits[node] = ast.BinOp(left=length, op=ast.Mult(), right=ast.Constant(count))
            case ast.Subscript(value=ast.Name(id=base) as owner, slice=index) if base == name:
                covered.add(owner)
                constant = literal(index)
                keys = scope[index.id] if isinstance(index, ast.Name) else (constant,)
                if not all(type(k) is int and -bound <= k < bound for k in keys):
                    return
                if all(-(width or 1) <= k < (width or 1) for k in keys):
                    continue
                if width and type(constant) is int:
                    edits[index] = ast.Constant(constant % width)
                else:
                    size = (ast.Constant(width) if width else
                            ast.Call(func=ast.Name(id="len", ctx=ast.Load()), args=[owner], keywords=[]))
                    key = ast.Name(id=index.id, ctx=ast.Load()) if isinstance(index, ast.Name) else ast.Constant(constant)
                    edits[index] = ast.BinOp(left=key, op=ast.Mod(), right=size)
            case ast.Name(id=base) if base == name and node not in covered:
                return
    return edits


def _factor_streams(scan, streams, fn, result, observer, scope):
    blocks = [scan.locals[name] for name in streams]
    widths = {len(block.fields) for block in blocks}
    count = min(block.count for block in blocks)
    # zip stops at the shortest input. Only complete, aligned periods
    # repeat. A separate indexed use may need the original extent.
    if (count == 1 or len(widths) != 1 or any(
            n not in scan.iterators for n in walk(fn) if isinstance(n, ast.Name) and n.id in streams)):
        return False
    ret = fn.body[-1]
    if isinstance(scope[result], Block):
        uniform = (len(fn.body) == 1 and (isinstance(ret.value, ast.Name)
                   or not ret.value.generators[0].ifs))
        width = next(iter(widths)) if uniform else None
        edits = _period_reads(observer, result, scope, scan.setup.literal, count, width)
        if edits is None:
            return False
        scan.projections.update(edits)
    elif scope[result] is int and not scan.wide:
        # Only += on an integer seed can produce this kind. Preserve
        # the seed once, with ordinary overflow guards on each step.
        seed = next(s.value for s in fn.body if assigned_name(s) == ret.value.id)
        delta = ret.value
        if scan.setup.literal(seed):
            delta = ast.BinOp(left=delta, op=ast.Sub(), right=seed)
        ret.value = ast.BinOp(left=delta, op=ast.Mult(), right=ast.Constant(count))
        if scan.setup.literal(seed):
            ret.value = ast.BinOp(left=seed, op=ast.Add(), right=ret.value)
    # For a reference, the last assignment in the first period also
    # wins in the last. An untouched initial value stays unchanged.
    return True


def compact(scan, fn, call, result, observer, scope, fresh):
    """Factor repeated inputs after proving every update and observer.

    The scan only reads its parameters and current elements. In particular
    no branch, key, appended value or assignment reads loop-carried state.
    """
    params = [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]
    streams = {node.id for node in scan.iterators}
    factor = _factor_streams(scan, streams, fn, result, observer, scope)
    shortened = {}

    for pos, name in enumerate(params):
        block = scan.locals[name]
        if not isinstance(block, Block) or block.count == 1:
            continue
        if name in streams:
            if not factor:
                continue
        else:
            edits = _period_reads(fn, name, scan.locals, scan.setup.literal, block.count, len(block.fields))
            if edits is None:
                continue
            scan.projections.update(edits)
        original = call.args[pos].id
        if original not in shortened:
            short = shortened[original] = next(fresh)
            scan.setup.values[short] = Block(block.fields, path=block.path)
        call.args[pos] = ast.Name(id=shortened[original], ctx=ast.Load())

    # Reuse the same period in the observer when all its reads fit.
    # Other arguments can still use the original full binding.
    for name, short in shortened.items():
        block = scope[name]
        edits = _period_reads(observer, name, scope, scan.setup.literal, block.count, len(block.fields))
        if edits is not None:
            scan.projections.update(edits)
            for node in walk(observer):
                if isinstance(node, ast.Name) and node.id == name:
                    node.id = short
    return min(scan.locals[name].count for name in streams) if factor else 1


class UniformMap:
    def __init__(self, size, value):
        self.size = size
        self.value = value


class _Factory:
    def __init__(self, field):
        self.field = field


class _Family:
    def __init__(self, factory, size):
        self.factory = factory
        self.size = size


def record(node, record_layout):
    # Reuse the ordinary class and slot checks. Require the only method
    # to store the only argument directly, with no receiver escape.
    layout = record_layout(node) if record_layout else None
    _require(layout and len(layout[0]) == 1 and set(layout[1]) == {"__init__"})
    init = next(stmt for stmt in node.body if isinstance(stmt, ast.FunctionDef))
    args = [*init.args.posonlyargs, *init.args.args]
    _require(plain(init) and len(args) == 2 and len(init.body) == 1
             and isinstance(init.body[0].value, ast.Name) and init.body[0].value.id == args[1].arg)
    return _Factory(layout[0][0])


def _integer(node, literal):
    value = literal(node)
    _require(type(value) is int)
    return value


def _extent(expr, literal, limit):
    match expr:
        case ast.Call(func=ast.Name(id="range"), args=[stop], keywords=[]):
            size = _integer(stop, literal)
            _require(0 < size <= limit)
            return size
    raise ValueError("unknown range")


def uniform(node, setup, limit):
    match node:
        case ast.Call(func=ast.Attribute(value=ast.Name(id="dict"), attr="fromkeys"),
                      args=[source, value], keywords=[]):
            return UniformMap(_extent(source, setup.literal, limit), setup.atom(value))


def _derived(node, index, size, values):
    # With a single proved base, an empty namespace and no custom hooks,
    # every derived class inherits the same direct initializer. No class
    # object can escape or be inspected by the program.
    match node:
        case ast.Call(func=ast.Name(id="type"), keywords=[], args=[
                ast.BinOp(left=ast.Constant(value=str() as prefix), op=ast.Add(),
                          right=ast.Call(func=ast.Name(id="str"), args=[ast.Name(id=i)], keywords=[])),
                ast.Tuple(elts=[ast.Name(id=base)]), ast.Dict(keys=[])]):
            factory = values.get(base)
            _require(i == index and prefix.isascii() and prefix.isidentifier()
                     and isinstance(factory, _Factory) and size <= 256)
            return _Family(factory, size)
    raise ValueError("unproven class construction")


def _choice(test, index, literal):
    if isinstance(test, ast.BinOp):
        k = _integer(test.right, literal)
        _require((isinstance(test.op, ast.BitAnd) or isinstance(test.op, ast.Mod) and k != 0))
        test = test.left
    _require(isinstance(test, ast.Name) and test.id == index)


def _source(node, setup):
    if isinstance(node, ast.Name):
        return setup.values.get(node.id)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        source = _source(node.value, setup)
        _require(isinstance(source, Block))
        parts = node.slice.lower, node.slice.upper, node.slice.step
        sl = slice(*(None if v is None else _integer(v, setup.literal) for v in parts))
        return source.window(range(source.extent)[sl])
    raise ValueError("unproven iteration source")


def comprehension(node, setup, local, limit):
    match node.generators:
        case [ast.comprehension(target=target, iter=it, ifs=[], is_async=0)]:
            pass
        case _:
            raise ValueError("unproven iteration")

    def binder(name):
        _require(local(name) and name not in setup.values)
        return name

    index = item = source = None
    match it:
        case ast.Call(func=ast.Name(id="range")) if isinstance(target, ast.Name):
            index = binder(target.id)
            size = _extent(it, setup.literal, limit)
        case ast.Call(func=ast.Name(id="enumerate"), args=[seq], keywords=[]):
            _require(isinstance(target, (ast.List, ast.Tuple)) and len(target.elts) == 2
                     and all(isinstance(t, ast.Name) for t in target.elts))
            index, item = (binder(t.id) for t in target.elts)
            _require(index != item)
            source = _source(seq, setup)
            _require(isinstance(source, (Block, _Family)))
            size = source.extent if isinstance(source, Block) else source.size
        case _:
            _require(isinstance(target, ast.Name))
            item = binder(target.id)
            source = _source(it, setup)
            _require(isinstance(source, Block))
            size = source.extent

    if isinstance(node.elt, ast.Call) and isinstance(node.elt.func, ast.Name) and node.elt.func.id == "type":
        return _derived(node.elt, index, size, setup.values)

    def constructor(expr):
        if isinstance(expr, ast.IfExp):
            _choice(expr.test, index, setup.literal)
            field = constructor(expr.body)
            _require(field == constructor(expr.orelse))
            return field
        _require(isinstance(expr, ast.Name))
        factory = source.factory if expr.id == item and isinstance(source, _Family) else setup.values.get(expr.id)
        _require(isinstance(factory, _Factory))
        return factory.field

    def project(expr):
        match expr:
            case ast.IfExp(test=test, body=yes, orelse=no):
                _choice(test, index, setup.literal)
                a, b = project(yes), project(no)
                _require((a.fields, a.count, a.path) == (b.fields, b.count, b.path))
                return a
            case ast.Call(func=fn, args=[arg], keywords=[]):
                field, child = constructor(fn), project(arg)
                return Block(child.fields, child.count, (field, *child.path))
            case ast.Tuple(elts=[arg]) | ast.List(elts=[arg]):
                child = project(arg)
                return Block(child.fields, child.count, (0, *child.path))
            case ast.Attribute(value=owner, attr=name):
                child = project(owner)
                _require(child.path and child.path[0] == name)
                return Block(child.fields, child.count, child.path[1:])
            case ast.Name(id=name) if name == item and isinstance(source, Block):
                return source
            case ast.Subscript(value=ast.Name(id=name), slice=key):
                block = setup.values.get(name)
                _require(isinstance(block, Block))
                period = size
                if isinstance(key, ast.BinOp) and isinstance(key.op, ast.Mod):
                    width = _integer(key.right, setup.literal)
                    _require(width > 0)
                    period = min(width, size)
                    key = key.left
                _require(isinstance(key, ast.Name) and key.id == index and period <= block.extent)
                if size % period:
                    _require(size <= 256)
                    fields = tuple(block.fields[i % period % len(block.fields)] for i in range(size))
                    return Block(fields, 1, block.path)
                result = block.window(range(period))
                return Block(result.fields, result.count * (size // period), result.path)
        raise ValueError("unproven projected field")

    return project(node.elt)

